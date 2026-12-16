"""Offline bounded candidate lane for explicitly requested balance sheets."""
from datetime import datetime, timezone
import json
import re
import sys

from run_primary_scope_live_v1 import (
    OLD, PREREG, ROOT, RUN, V10_SOURCE, check, exclusive, file_hash, loaded_input,
    make_payloads, read, records, registration,
)
from finagent_pilot.retrieval import SourceDocument, source_helpers
from finagent_primary_scope import _ALTERNATIVE, _BALANCE, _SCOPE, _dates, _label, _plain, _same_phrase


_TITLE = re.compile(r'^\s*(?:bang can doi(?: ke toan)?|bao cao tinh hinh tai chinh)\b')
_EXCEPTION = re.compile(r'\b(?:khong (?:lay|dung|hoi|chap nhan|cho phep)|khong phai|loai tru)\b')


def boundary(event, args):
    if event in ('socket.connect', 'socket.getaddrinfo', 'urllib.Request'):
        raise RuntimeError('offline catalog probe cannot use a network')
    if event == 'open' and args and isinstance(args[0], (str, bytes)):
        path = args[0].decode(errors='replace') if isinstance(args[0], bytes) else args[0]
        if any(part.startswith(('qa_gold', 'fpt')) for part in path.replace('\\', '/').casefold().split('/')):
            raise RuntimeError('offline catalog probe cannot read Gold or FPT')


def statement_witness(index, table, info):
    # Existing context index bounds these blocks after the previous table and
    # before this table on the same page. Require an actual heading line.
    context = index['contexts'][table['table_id']]
    if context['scope_conflict']:
        return None
    scope = info['scope'].get('value') if info['scope']['status'] == 'VERIFIED' else None
    local = {f['proof']['source_unit_id'] for f in info['headings']
             if f['proof']['kind'] == 'LOCAL_SOURCE_HEADING'}
    for row in reversed(context['rows']):
        if row['source_unit_id'] not in local:
            continue
        for line in row['text'].splitlines():
            normalized = _plain(line).strip('*_ ')
            if _TITLE.match(normalized) and not re.search(r'\b(?:rui ro|ngoai te|dia ly)\b', normalized):
                return {'source_id': row['source_unit_id'], 'quote': line, 'scope': scope}
    return None


def candidates(document, question, confirmed):
    text = _EXCEPTION.split(_plain(' '.join((question, *confirmed))), maxsplit=1)[0]
    dates = _dates(text)
    scopes = set(_SCOPE.findall(text))
    if (not _BALANCE.search(text) or _ALTERNATIVE.search(text) or not dates or len(scopes) > 1 or
            re.search(r'\b(?:rui ro tien te|bang ngoai te|truoc du phong|hop nhat hay rieng)\b', text)):
        return {'reason': 'OUTSIDE_EXPLICIT_STATEMENT_DATE_ROUTE', 'matches': []}
    expected_scope = {'rieng': 'separate', 'hop nhat': 'consolidated'}.get(next(iter(scopes), None))
    resolver = source_helpers(ROOT)['resolver']
    matches = []
    labels_seen = set()
    for chunk, info in document.metadata['candidates'].items():
        if info['source_type'] != 'table' or info['status'] != 'VERIFIED':
            continue
        table = document.index['tables'].get(info.get('table_id'))
        if not table:
            continue
        heading = statement_witness(document.index, table, info)
        if not heading or (expected_scope and heading['scope'] != expected_scope):
            continue
        features = {}
        for feature in info['metrics']:
            proof = feature['proof']
            sid = proof['source_unit_id']
            label = _label(feature['phrase'])
            located = document.index['cells'].get(sid)
            source = document.index['registry'].get(sid, {})
            if (located and located[0] == table['table_id'] and _same_phrase(label, text)
                    and proof['exact_quote'] in source.get('text', '')):
                key = (located[1]['row'], label)
                features[key] = {'source_id': sid, 'quote': proof['exact_quote']}
                labels_seen.add(label)
        for (row, label), proof in features.items():
            by_date = {}
            for sid in info['numeric_source_ids']:
                table_id, cell = document.index['cells'][sid]
                if table_id != table['table_id'] or cell['row'] != row:
                    continue
                identity = {'candidate_id': sid, 'source_document_id': document.source_document_id,
                            'table_id': table_id, 'row': row, 'col': cell['col'],
                            'page': table['page'], 'value': cell['markdown']}
                period = resolver.resolve_source_context(identity, document.index)['period']
                value = period.get('value') or {}
                day = value.get('period_end')
                headers = [w for w in period['witnesses'] if w['kind'] == 'CANONICAL_COLUMN_HEADER']
                if (period['status'] == 'VERIFIED' and value.get('period_kind') == 'instant' and day in dates
                        and any(day in _dates(w['exact_quote']) for w in headers)):
                    by_date.setdefault(day, []).append({'source_id': sid, 'headers': headers})
            if all(len(by_date.get(day, ())) == 1 for day in dates):
                matches.append({'chunk_id': chunk, 'table_id': table['table_id'], 'page': table['page'],
                                'title': heading, 'metric': proof, 'normalized_metric': label,
                                'period_cells': {day: by_date[day][0] for day in sorted(dates)}})
    maximal = {label for label in labels_seen if not any(label != other and _same_phrase(label, other)
                                                        for other in labels_seen)}
    matches = [item for item in matches if item['normalized_metric'] in maximal] if len(maximal) == 1 else []
    return {'reason': 'UNIQUE_SOURCE_WITNESS' if len(matches) == 1 else
            'MISSING_OR_AMBIGUOUS_SOURCE_WITNESS', 'matches': matches}


def main():
    sys.addaudithook(boundary)
    payloads = make_payloads()
    registration(payloads)
    audit_path = RUN / 'acb_v10_pool_audit.json'
    audit = read(audit_path)
    check(audit['primary_scope_preregistration_sha256'] == file_hash(PREREG), 'audit provenance changed')
    expected = {r['case_id']: r for r in audit['records']}
    archives = records(OLD)
    docs = {}
    results = []
    for (case, turn), (doc, record) in archives.items():
        answer = (record.get('answer') or {}).get('payload', {}).get('result')
        if not answer:
            continue
        key = f'{case}_t{turn}'
        _, artifact = loaded_input((doc, record), V10_SOURCE)
        query_context = record['answer']['payload']['query_context']
        confirmed = [r['value'] for r in query_context['clarifications']
                     if r['confirmed'] is True and r['document_id'] == doc]
        if doc not in docs:
            docs[doc] = SourceDocument(ROOT, doc)
        result = candidates(docs[doc], record['question'], confirmed)
        trace = artifact['retrieval_trace']
        baseline = trace['top5_ids']
        chosen = result['matches'][0] if len(result['matches']) == 1 else None
        extra = chosen['chunk_id'] if chosen and chosen['chunk_id'] not in baseline else None
        projected = [*baseline[:4], extra] if extra else baseline
        results.append({'case_id': key, 'document_id': doc, 'reason': result['reason'],
                        'baseline_top5': baseline, 'projected_top5': projected,
                        'supplemental_match': chosen, 'displaced_top5': baseline[-1] if extra else None,
                        'target_present_before': expected[key]['target_chunk_id'] in baseline if key in expected else None,
                        'target_present_after': expected[key]['target_chunk_id'] in projected if key in expected else None})
    focus = [row for row in results if row['case_id'] in expected]
    check(len(focus) == len(expected) == 4, 'missing required focus case')
    lookup = {meta['case_id']: meta['original_question'] for meta, _, _ in payloads}
    controls = {name: candidates(docs['acb_dev2'], question, ())
                for name, question in {
                    'equivalent_note_allowed': lookup['A02_EQUIVALENT'],
                    'explicit_foreign_currency_table': lookup['A02_FX_SUBTOTAL'],
                    'unsupported_date': lookup['A02_t1'].replace('30/06/2025', '30/06/2023'),
                    'wrong_scope': lookup['A02_t1'].replace('riêng', 'hợp nhất'),
                }.items()}
    check(all(not result['matches'] for result in controls.values()), 'statement lane altered an ineligible contrast')
    output = RUN / 'acb_statement_catalog_probe_r1.json'
    receipt = {'status': 'OFFLINE_FIXED_TOP5_SOURCE_CATALOG_PROJECTION',
               'created_at': datetime.now(timezone.utc).isoformat(), 'audit_sha256': file_hash(audit_path),
               'script_sha256': file_hash(__file__), 'catalogs': {doc: d.catalog_identity for doc, d in docs.items()},
               'records': results, 'negative_controls': controls,
               'target_top5_before': sum(row['target_present_before'] for row in focus),
               'target_top5_after': sum(row['target_present_after'] for row in focus),
               'other_top5_changed': sum(row['baseline_top5'] != row['projected_top5']
                                         for row in results if row['case_id'] not in expected),
               'provider_calls': 0, 'embedding_calls': 0, 'Gold_reads': 0, 'FPT_reads': 0,
               'live_retrieval_run': False, 'answer_accuracy_measured': False, 'production_approved': False}
    exclusive(output, receipt)
    print(json.dumps({k: v for k, v in receipt.items() if k not in ('records', 'catalogs')}))


if __name__ == '__main__':
    main()
