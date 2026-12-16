"""Source-only supplemental lane for explicitly requested balance sheets."""

import re

from finagent_primary_scope import _ALTERNATIVE, _BALANCE, _SCOPE, _dates, _label, _plain, _same_phrase


VERSION = 'explicit_statement_catalog_v1'
_TITLE = re.compile(r'^(?:bang can doi(?: ke toan)?|bao cao tinh hinh tai chinh)\b')
_EXCEPTION = re.compile(r'\b(?:khong (?:lay|dung|hoi|chap nhan|cho phep)|khong phai|loai tru)\b')
_OUTSIDE = re.compile(r'\b(?:rui ro tien te|bang ngoai te|truoc du phong|hop nhat hay rieng)\b')


def _title(index, table, info):
    context = index['contexts'][table['table_id']]
    if context['scope_conflict']:
        return None
    scope = info['scope']['value'] if info['scope']['status'] == 'VERIFIED' else None
    local = {f['proof']['source_unit_id'] for f in info['headings'] if f['proof']['kind'] == 'LOCAL_SOURCE_HEADING'}
    for row in reversed(context['rows']):
        if row['source_unit_id'] not in local:
            continue
        for line in row['text'].splitlines():
            label = _plain(line).strip('*_ ')
            if _TITLE.match(label) and not re.search(r'\b(?:rui ro|ngoai te|dia ly)\b', label):
                return {'source_id': row['source_unit_id'], 'quote': line, 'scope': scope}
    return None


def _period_cells(index, table, source_ids, row, dates, resolve):
    by_date = {}
    for sid in source_ids:
        table_id, cell = index['cells'][sid]
        if table_id != table['table_id'] or cell['row'] != row:
            continue
        identity = {'candidate_id': sid, 'source_document_id': index['source_document_id'],
                    'table_id': table_id, 'page': table['page'], 'row': row,
                    'col': cell['col'], 'value': cell['markdown']}
        period = resolve(identity, index)['period']
        value = period.get('value') or {}
        day = value.get('period_end')
        if period['status'] != 'VERIFIED' or value.get('period_kind') != 'instant' or day not in dates:
            continue
        headers = [{'source_id': w['source_unit_id'], 'quote': w['exact_quote']}
                   for w in period['witnesses'] if w['kind'] == 'CANONICAL_COLUMN_HEADER'
                   and day in _dates(w['exact_quote'])
                   and w['exact_quote'] in index['registry'].get(w['source_unit_id'], {}).get('text', '')]
        if headers:
            by_date.setdefault(day, []).append({'source_id': sid, 'headers': headers})
    if all(len(by_date.get(day, ())) == 1 for day in dates):
        return {day: by_date[day][0] for day in sorted(dates)}
    return None


def choose(document, original, confirmed, resolve):
    text = _EXCEPTION.split(_plain(' '.join((original, *confirmed))), maxsplit=1)[0]
    dates = _dates(text)
    scopes = set(_SCOPE.findall(text))
    if not _BALANCE.search(text) or _ALTERNATIVE.search(text) or not dates or len(scopes) > 1 or _OUTSIDE.search(text):
        return {'reason': 'OUTSIDE_EXPLICIT_STATEMENT_DATE_ROUTE', 'selection': None}
    scope = {'rieng': 'separate', 'hop nhat': 'consolidated'}.get(next(iter(scopes), None))
    index = document.index
    labels, matches = set(), []
    for chunk_id, item in document.metadata['candidates'].items():
        if item['source_type'] != 'table' or item['status'] != 'VERIFIED':
            continue
        table = index['tables'].get(item.get('table_id'))
        if table is None:
            continue
        heading = _title(index, table, item)
        if heading is None or (scope is not None and heading['scope'] != scope):
            continue
        features = {}
        for feature in item['metrics']:
            proof = feature['proof']
            sid = proof['source_unit_id']
            label = _label(feature['phrase'])
            located = index['cells'].get(sid)
            if (located is None or located[0] != table['table_id'] or not _same_phrase(label, text)
                    or proof['exact_quote'] not in index['registry'].get(sid, {}).get('text', '')):
                continue
            labels.add(label)
            features[(located[1]['row'], label)] = {'source_id': sid, 'quote': proof['exact_quote']}
        for (row, label), proof in features.items():
            cells = _period_cells(index, table, item['numeric_source_ids'], row, dates, resolve)
            if cells is not None:
                matches.append({'chunk_id': chunk_id, 'table_id': table['table_id'], 'page': table['page'],
                                'title': heading, 'metric': proof, 'normalized_metric': label, 'period_cells': cells})
    maximal = {label for label in labels if not any(label != other and _same_phrase(label, other) for other in labels)}
    matches = [x for x in matches if x['normalized_metric'] in maximal] if len(maximal) == 1 else []
    if len(matches) == 1:
        return {'reason': 'UNIQUE_SOURCE_WITNESS', 'selection': matches[0]}
    return {'reason': 'MISSING_OR_AMBIGUOUS_SOURCE_WITNESS', 'selection': None}
