"""Choose one primary figure for explicitly scoped financial lookups."""

from collections import defaultdict
import re

from finagent_source_aware.scope import ScopeIndex, _dates, _number, _plain, _span, _TOTAL


VERSION = 'primary_source_scope_v1'
_BALANCE = re.compile(r'\b(?:bang can doi(?: ke toan)?|bao cao tinh hinh tai chinh)\b')
_FX = re.compile(r'\b(?:bang (?:phan tich )?rui ro tien te|bang (?:phan tich )?ngoai te)\b')
_FX_TOTAL = re.compile(r'\b(?:tong(?: cong)?|toan bo)\b')
_CURRENCY_FILTER = re.compile(r'\b(?:usd|eur|jpy|aud|cad|sgd|gbp|hkd|chf|cny)\b')
_ALTERNATIVE = re.compile(r'\b(?:co the|cho phep|chap nhan|duoc dung)\b.{0,100}'
                          r'\b(?:thuyet minh|nguon khac|bang khac|nguon tuong duong)\b')
_COMPARISON = re.compile(r'\b(?:chenh lech|chenh nhau|so voi|so sanh|thay doi|tang hay giam|tang truong)\b')
_QUANT = re.compile(r'\b(?:bao nhieu|so du|muc nao|cho toi so)\b')
_SCOPE = re.compile(r'\b(rieng|hop nhat)\b')
_UNIT = {'vnd': 'VND', 'million_vnd': 'Triệu VND', 'thousand_vnd': 'Nghìn VND',
         'billion_vnd': 'Tỷ VND'}
_UNIT_IN_TEXT = re.compile(r'\b(?:(trieu|nghin|ngan|ty) )?(?:vnd|dong viet nam)\b')
_UNIT_SCALE = {'': 'vnd', 'trieu': 'million_vnd', 'nghin': 'thousand_vnd',
               'ngan': 'thousand_vnd', 'ty': 'billion_vnd'}


def _label(text):
    return re.sub(r'\s+(?:(?:trieu|nghin|ty) )?vnd$', '', re.sub(r'\s*\([ivxlcdm]+\)$', '',
                  re.sub(r'^\s*(?:\d+|[ivxlcdm]+)[.)]\s+', '', _plain(text)))).strip()


def _same_phrase(label, question):
    return len(label.split()) >= 2 and bool(re.search(r'(?<!\w)' + re.escape(label) + r'(?!\w)', question))


def _verified(index, cell, dimension):
    state = index.periods.get(cell['source_id'], {}).get(dimension) or {}
    if state.get('status') != 'VERIFIED':
        return None, []
    ids = []
    for witness in state.get('witnesses', []):
        sid = witness.get('source_unit_id')
        entry = index.catalog.get(sid, {})
        quote = witness.get('exact_quote')
        if quote and quote in entry.get('text', '') and sid != cell['source_id']:
            ids.append(sid)
    return (state['value'], ids) if ids else (None, [])


def _report_title(index, context, table):
    for item in context:
        source = index.catalog.get(item.get('source_unit_id'), {})
        quote = source.get('text', '')
        # A registered same-page report heading is a witness for the note's
        # scope. A mention of another report elsewhere on the page is not.
        if (source.get('page') == table.get('page') and quote == item.get('quote')
                and re.search(r'(?im)^\s*thuyet minh bao cao tai chinh (?:rieng|hop nhat)\b',
                              '\n'.join(_plain(line) for line in quote.splitlines()))):
            start, end = _span(table).get('start'), _span(source).get('end')
            if type(start) is int and type(end) is int and end <= start:
                yield source


def _id(value):
    return value['source_id']


def _balance_title(index, table, context):
    sources = []
    for item in context:
        source = index.catalog.get(item.get('source_unit_id'), {})
        if source.get('page') == table.get('page') and source.get('text') == item.get('quote'):
            sources.append(source)
    start = _span(table).get('start')
    if type(start) is not int:
        return None
    # A page-local unit line can sit between a statement heading and table.
    # The two consecutive registered spans must still be adjacent.
    for unit in sources:
        unit_start, unit_end = _span(unit).get('start'), _span(unit).get('end')
        if (type(unit_start) is not int or type(unit_end) is not int or not 0 <= start - unit_end <= 10
                or not re.fullmatch(r'don vi(?: tinh)?\s*:\s*(?:(?:trieu|nghin|ngan|ty) )?vnd',
                                    _plain(unit['text']))):
            continue
        for heading in sources:
            end = _span(heading).get('end')
            if (type(end) is int and 0 <= unit_start - end <= 10
                    and _BALANCE.match(_plain(heading['text']).strip('*_ '))):
                return heading
    return None


def _continued_unit(index, table, title, rows, by_table, contexts):
    normalized = _plain(title['text'].replace('*', '').replace('_', ''))
    if not re.search(r'\btiep theo\b', normalized):
        return None, []
    identity = re.sub(r'\s*\(tiep theo\)\s*', ' ', normalized).strip()
    header = tuple((s['col'], _plain(s['text'])) for s in sorted(rows[min(rows)], key=lambda x: x['col'])
                   if s['col'] > 0)
    if len(header) < 2 or not any(_dates(text) for _, text in header):
        return None, []
    proofs = []
    for tid, candidate_rows in by_table.items():
        earlier = index.catalog[tid]
        if not 0 < table['page'] - earlier['page'] <= 3:
            continue
        same_header = tuple((s['col'], _plain(s['text'])) for s in
                            sorted(candidate_rows[min(candidate_rows)], key=lambda x: x['col']) if s['col'] > 0)
        if same_header != header:
            continue
        context = contexts.get(tid, ())
        preceding = _balance_title(index, earlier, context)
        if not preceding or _plain(preceding['text'].replace('*', '').replace('_', '')) != identity:
            continue
        for item in context:
            unit = index.catalog.get(item.get('source_unit_id'), {})
            quote = unit.get('text', '')
            units = _UNIT_IN_TEXT.findall(_plain(quote))
            start, end = _span(unit).get('start'), _span(unit).get('end')
            if (quote == item.get('quote') and unit.get('page') == earlier['page'] and len(units) == 1
                    and re.match(r'^don vi(?: tinh)?\s*:', _plain(quote)) and type(start) is int and type(end) is int
                    and 0 <= start - _span(preceding)['end'] <= 10 and 0 <= _span(earlier)['start'] - end <= 10):
                proofs.append((_UNIT_SCALE[units[0]], [_id(preceding), _id(unit)]))
    return proofs[0] if proofs and len({unit for unit, _ in proofs}) == 1 else (None, [])


def _choices(index, prepared, question, role, allow_equivalent, scope, dates):
    by_table = defaultdict(lambda: defaultdict(list))
    for source in index.catalog.values():
        if source.get('locator_precision') == 'CELL' and source.get('table_id') in index.tables:
            by_table[source['table_id']][source['row']].append(source)
    contexts = {}
    for hit in prepared['evidence_payload']['evidence_top5']:
        key = index.catalog.get(hit['evidence_id'], {}).get('table_id')
        if key in index.tables:
            contexts[key] = hit['source_context']['items']

    choices, seen_labels, roles, seen_dates = [], set(), set(), set()
    for tid, rows in by_table.items():
        state, table = index.tables[tid], index.catalog[tid]
        title = state.get('title') or _balance_title(index, table, contexts.get(tid, ()))
        foreign = state.get('foreign') or {}
        inherited_unit, inherited_ids = (_continued_unit(index, table, title, rows, by_table, contexts)
                                          if title and role == 'BALANCE' else (None, []))
        note_titles = list(_report_title(index, contexts.get(tid, ()), table))
        row_items = [(r, s) for r, row in rows.items() for s in row if s['col'] == 0]
        provision = [(r, s) for r, s in row_items if re.match(r'^tru\s*:\s*du phong\b', _plain(s['text']))]
        for row_no, row in rows.items():
            leading = [s for s in row if s['col'] <= 2 and _same_phrase(_label(s['text']), question)]
            seen_labels.update(_label(s['text']) for s in leading)
            net = next((s for s in row if s['col'] == 0 and _label(s['text']) == 'gia tri rong'), None)
            for cell in row:
                if _number(cell['text']) is None or cell['col'] <= 0:
                    continue
                proofs, name, kind = [], None, None
                period, period_ids = _verified(index, cell, 'period')
                actual = (period or {}).get('period_end')
                declared = None
                if role == 'BALANCE' and title and not foreign and row_no not in state['basis'] and row_no not in state['geo']:
                    name = next((s for s in leading if s['col'] < cell['col']), None)
                    if name:
                        kind, declared, proofs = 'BALANCE', title, [title, name]
                elif role == 'FX_TOTAL' and foreign and row_no > foreign['header_row']:
                    header = next((s for s in rows[foreign['header_row']] if s['col'] == cell['col']
                                   and _plain(s['text']) in _TOTAL), None)
                    name = next((s for s in leading if s['col'] == 0), None)
                    if name and header:
                        kind, proofs = 'FX_TOTAL', [name, header]
                        # Make the currency-only basis inspectable alongside the total.
                        proofs.extend(index.catalog[w['source_id']] for w in foreign['witnesses'])
                elif role == 'BALANCE' and allow_equivalent and net and not foreign and note_titles:
                    # A net row after explicit risk-provision deduction, with
                    # the requested metric in the owning column, proves more
                    # than a similarly named component or matching number.
                    name = next((index.catalog[sid] for sid in period_ids
                                 if index.catalog[sid].get('table_id') == tid
                                 and index.catalog[sid].get('col') == cell['col']
                                 and _same_phrase(_label(index.catalog[sid]['text']), question)), None)
                    preceding = next((s for r, s in provision if r == row_no - 1), None)
                    if name and preceding and re.search(r'\b(?:tai san tai chinh noi bang|chat luong tin dung)\b',
                            _plain(note_titles[0]['text'])):
                        kind, declared = 'EQUIVALENT_NET_NOTE', note_titles[0]
                        proofs = [declared, name, net, preceding]
                        seen_labels.add(_label(name['text']))
                if not kind:
                    continue
                if declared is None and len(note_titles) == 1:
                    declared = note_titles[0]
                    proofs.append(declared)
                if scope and (not declared or set(_SCOPE.findall(_plain(declared['text']))) != scope):
                    continue
                roles.add(kind)
                if actual:
                    seen_dates.add(actual)
                if not actual or actual not in dates or period.get('period_kind') != 'instant':
                    continue
                unit, unit_ids = _verified(index, cell, 'unit')
                unit_state = (index.periods.get(_id(cell), {}).get('unit') or {}).get('status')
                if not unit and kind == 'BALANCE' and unit_state in (None, 'UNRESOLVED'):
                    unit, unit_ids = inherited_unit, inherited_ids
                choices.append({'cell': cell, 'name': name, 'label': _label(name['text']),
                    'kind': kind, 'date': actual, 'unit': unit, 'unit_ids': unit_ids,
                    'unit_contradicted': unit_state == 'CONTRADICTED',
                    'sources': list(dict.fromkeys([_id(cell), *map(_id, proofs), *period_ids, *unit_ids]))})
    # When both a parent and a specific submetric appear, matching the parent
    # cannot rescue the submetric, even when the parent has a better source.
    distinct = {label for label in seen_labels if not any(
        other != label and _same_phrase(label, other) for other in seen_labels)}
    choices = [c for c in choices if c['label'] in distinct]
    return choices, roles, seen_dates, distinct


def _already_primary(parsed, choice, index):
    claims = parsed.get('claims') or []
    if parsed.get('status') != 'ANSWER_DRAFT' or len(claims) != 1 or choice['kind'] != 'BALANCE':
        return False
    claim = claims[0]
    if _id(choice['cell']) not in claim['source_ids'] or not _same_phrase(choice['label'], _plain(claim['text'])):
        return False
    dates = _dates(claim['text'])
    if dates and dates != {choice['date']}:
        return False
    # Permit an already supported V10 draft whose unit declaration is a
    # canonical citation even when the cell unit resolver is unresolved.
    cited_units = set()
    for sid in claim['source_ids']:
        source = index.catalog[sid]
        number = _number(source['text']) if source.get('locator_precision') == 'CELL' else None
        if number is not None and sid != _id(choice['cell']):
            if number != _number(choice['cell']['text']) or index._violations(claim['text'], claim['text'], source):
                return False
        if source.get('locator_precision') != 'CELL' and re.match(r'^don vi(?: tinh)?\s*:', _plain(source['text'])):
            cited_units.update(_UNIT_SCALE[m] for m in _UNIT_IN_TEXT.findall(_plain(source['text'])))
    from finagent_source_aware.scope import _DATE_ISO, _DATE_VN, _NUM, _numkey
    numbers = [_numkey(m.group()) for m in _NUM.finditer(_DATE_ISO.sub('', _DATE_VN.sub('', _plain(claim['text']))))]
    claim_units = {_UNIT_SCALE[m] for m in _UNIT_IN_TEXT.findall(_plain(claim['text']))}
    expected_units = {choice['unit']} if choice['unit'] else cited_units
    return (numbers == [_number(choice['cell']['text'])] and len(expected_units) == 1
            and claim_units == expected_units and not index.contradictions(claim['text'], claims))


def refine_answer(prepared, parsed, original_question, *, confirmed=(), resolved_question=None, parse=None):
    """Pure postprocessing over exactly the admitted input; never call a provider."""
    if parse is None:
        from source_id_contract_v1 import parse_id_answer as parse

    def unchanged(reason):
        return parsed, {'action': 'PRESERVE', 'reason': reason, 'source_ids': []}

    def hold(reason, text, *, review=False):
        result = parse({'status': 'ABSTAIN', 'claims': []}, prepared)
        result.update(status='NEEDS_REVIEW' if review else 'ABSTAIN', answer_text=text, raw_model_output=None)
        return result, {'action': 'NEEDS_REVIEW' if review else 'NEEDS_SOURCE', 'reason': reason, 'source_ids': []}

    if parsed.get('status') not in {'ANSWER_DRAFT', 'ABSTAIN'}:
        return unchanged('KEEP_CONTRACT_OR_OPERATIONAL_OUTCOME')
    user = ' '.join((original_question, *(x for x in confirmed if isinstance(x, str))))
    question = _plain(user)
    affirmative = re.split(r'\b(?:khong phai|khong (?:lay|dung|hoi|chap nhan|cho phep)|loai tru)\b',
                           question, maxsplit=1)[0]
    if not _QUANT.search(affirmative):
        return unchanged('NOT_AN_EXPLICIT_NUMERIC_LOOKUP')
    equivalent = bool(_ALTERNATIVE.search(affirmative))
    role = 'BALANCE' if _BALANCE.search(affirmative) else 'FX_TOTAL' if _FX.search(affirmative) else None
    if role is None:
        return unchanged('NO_EXPLICIT_SUPPORTED_SOURCE_REQUIREMENT')
    if role == 'FX_TOTAL' and (not _FX_TOTAL.search(affirmative) or _CURRENCY_FILTER.search(affirmative)):
        return unchanged('CURRENCY_COLUMN_LOOKUP_OUTSIDE_TOTAL_POLICY')
    if re.search(r'\b(?:truoc du phong|chua tru du phong|gia tri gop|gross)\b', affirmative):
        return unchanged('GROSS_BASIS_OUTSIDE_PRIMARY_POLICY')
    dates = _dates(affirmative)
    scope = set(_SCOPE.findall(affirmative))
    if not dates or len(scope) > 1:
        return unchanged('PERIOD_OR_SCOPE_NOT_EXPLICIT')
    comparison = len(dates) > 1 or bool(_COMPARISON.search(affirmative))
    if comparison and len(dates) < 2:
        return unchanged('COMPARISON_NOT_IN_SCALAR_POLICY')
    index = ScopeIndex(prepared)
    choices, roles, seen_dates, labels = _choices(index, prepared, affirmative, role, equivalent, scope, dates)
    if len(labels) > 1:
        return unchanged('MULTIPLE_REQUESTED_METRICS_OUTSIDE_SCALAR_POLICY')
    if not dates.issubset({c['date'] for c in choices}):
        what = 'bảng cân đối được hỏi' if role == 'BALANCE' else 'bảng rủi ro tiền tệ được hỏi'
        missing = ('kỳ được yêu cầu trong ' if seen_dates and not dates.issubset(seen_dates)
                   else 'dòng chỉ tiêu hoặc kỳ trong ' if roles else 'nguồn chứng minh từ ')
        reason = ('REQUIRED_PERIOD_NOT_PROVEN' if seen_dates and not dates.issubset(seen_dates)
                  else 'REQUIRED_METRIC_OR_PERIOD_NOT_PROVEN' if roles else 'REQUIRED_TABLE_NOT_PROVEN')
        return hold(reason,
                    f'Chưa đủ {missing}{what} trong các đoạn đã tìm được.')
    if comparison:
        return unchanged('COMPARISON_INPUT_AVAILABLE_CALCULATION_OUTSIDE_POLICY')
    if any(c['kind'] == 'BALANCE' for c in choices):
        choices = [c for c in choices if c['kind'] == 'BALANCE']
    if any(c['unit_contradicted'] for c in choices):
        return hold('EXPLICIT_PRIMARY_UNIT_CONFLICT', 'Đơn vị của ô số có bằng chứng mâu thuẫn. Cần đối chiếu nguồn.', review=True)
    # Multiple metrics or amounts require review; do not choose by rank.
    values = {(c['label'], _number(c['cell']['text'])) for c in choices}
    units = {c['unit'] for c in choices if c['unit']}
    if len(values) != 1 or len(units) > 1:
        return hold('COMPETING_PRIMARY_SOURCE_VALUES', 'Có nhiều số liệu phù hợp nhưng chưa thống nhất. Cần đối chiếu bảng nguồn.', review=True)
    if any(_already_primary(parsed, c, index) for c in choices):
        return unchanged('EXISTING_SINGLE_PRIMARY_HAS_CANONICAL_CELL')
    chosen = next((c for c in choices if c['unit'] in _UNIT), None)
    if chosen is None:
        return hold('PRIMARY_PRESENT_UNIT_NOT_PROVEN', 'Đã tìm thấy ô số, nhưng chưa xác minh được đơn vị từ nguồn.')
    value = chosen['cell']['text'].strip()
    name = re.sub(r'\s+', ' ', re.sub(r'<[^>]*>', ' ', chosen['name']['text'])).strip()
    name = re.sub(r'^(?:\d+|[ivxlcdm]+)[.)]\s+|\s+(?:(?:Triệu|Nghìn|Tỷ) )?(?:VND|VNĐ)$', '', name, flags=re.I)
    day = '/'.join(reversed(chosen['date'].split('-')))
    attribution = {'BALANCE': 'trên bảng cân đối', 'EQUIVALENT_NET_NOTE': 'theo giá trị ròng trong thuyết minh',
                   'FX_TOTAL': 'tại cột tổng của bảng rủi ro tiền tệ'}[chosen['kind']]
    text = f'{name} tại ngày {day}, {attribution}, là {value} {_UNIT[chosen["unit"]]}.'
    result = parse({'status': 'ANSWER', 'claims': [{'text': text, 'source_ids': chosen['sources']}]}, prepared)
    if result.get('status') != 'ANSWER_DRAFT':
        return hold('PRIMARY_CITATION_CONTRACT_NOT_VALID', 'Chưa thể dẫn nguồn đầy đủ cho số liệu chính.', review=True)
    return result, {'action': 'REPLACE_PRIMARY', 'reason': chosen['kind'],
                    'source_ids': chosen['sources'], 'primary_cell_id': _id(chosen['cell'])}
