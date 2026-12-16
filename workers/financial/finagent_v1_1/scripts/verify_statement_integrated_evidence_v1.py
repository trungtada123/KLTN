"""Verify locked source IDs, route geometry and rendered-page identity."""
from collections import Counter
import json

from finagent_pilot_visual.geometry import source_location
from run_statement_integrated_eval_v1 import (
    ARMS, PREREG, ROOT, RUN_ROOT, check, exclusive, file_hash, lines, read,
)


def main():
    attempt = RUN_ROOT / 'live_attempt_001'
    lock = read(attempt / 'predictions_lock.json')
    outcome = attempt / 'paired_outcomes.jsonl'
    check(lock['status'] == 'LOCKED_STATEMENT_INTEGRATED_PAIRED_OUTCOMES'
          and lock['outcomes_sha256'] == file_hash(outcome)
          and lock['preregistration_sha256'] == file_hash(PREREG), 'output lock mismatch')
    audit_path = attempt / 'source_access.jsonl'
    audit = lines(audit_path)
    check(file_hash(audit_path) == lock['source_audit_sha256']
          and audit[-1]['event'] == 'PILOT_AUDIT_CLOSED' and audit[-1]['denied_count'] == 0,
          'source boundary was not cleanly closed')
    metadata = read(ROOT / 'configs/pilot_source_manifest.json')
    registered = {}
    from finagent_pilot.retrieval import resolve_path
    for doc, config in metadata['documents'].items():
        source = resolve_path(config['registry_path'], ROOT)
        pins = {resolve_path(p, ROOT): digest for p, digest in config['input_pins'].items()}
        check(file_hash(source) == pins[source], 'canonical registry hash mismatch')
        registered[doc] = {row['source_unit_id']: row for row in lines(source)}
    counts = Counter()
    records = []
    for case in lines(outcome):
        for arm in ARMS:
            row = case['arms'][arm]
            result = (((row.get('answer') or {}).get('payload') or {}).get('result') or {})
            catalogs = result.get('source_catalog') or {}
            doc = row.get('document_id')
            source_opens = {r['source_id']: r for r in row.get('source_open') or []}
            pages = {r['page']: r for r in row.get('source_pages') or []}
            defects = []
            for citation in result.get('citations') or []:
                sid = citation['source_id']
                source = catalogs[sid]
                check(citation['quote'] == source['text'], 'citation input quote mismatch')
                if source.get('locator_precision') in ('CELL', 'TABLE', 'BLOCK'):
                    canonical = registered[doc][sid]
                    check(source['text'] == canonical['text'] and source['page'] == canonical['page'],
                          'citation differs from registered source')
                    check(source.get('grounding') == canonical.get('grounding'), 'citation geometry differs from registry')
                    if source.get('locator_precision') == 'CELL':
                        check(all(source[key] == canonical['table'][key] for key in ('table_id', 'row', 'col')),
                              'citation cell coordinate mismatch')
                opened = source_opens.get(sid)
                if source.get('locator_precision') != 'CELL' and opened is None:
                    continue
                counts['citation_sources_checked'] += 1
                if not opened or opened['http_status'] != 200:
                    defects.append({'source_id': sid, 'stage': 'SOURCE_OPEN_NOT_COMPLETED',
                                    'http_status': opened.get('http_status') if opened else None})
                    continue
                payload = opened['payload']
                geometry = payload['page_geometry']
                exact = source_location(source, page_count=geometry['page_count'])
                check(all(payload[key] == exact[key] for key in ('source_id', 'source_document_id', 'pdf_page', 'boxes',
                                                                  'granularity', 'status')),
                      'source-open result differs from canonical page/box')
                counts['canonical_geometry_verified'] += 1
                page = pages.get(payload['pdf_page'])
                if not page or page.get('png_valid') is not True:
                    defects.append({'source_id': sid, 'stage': 'PNG_PAGE_NOT_COMPLETED'})
                    continue
                png = attempt / 'source_pages' / f'{arm}_{case["case_id"]}_{page["page"]}.png'
                check(file_hash(png) == page['sha256'] and png.read_bytes().startswith(b'\x89PNG\r\n\x1a\n'),
                      'rendered page hash or encoding differs')
                counts['source_page_identity_verified'] += 1
            records.append({'case_id': case['case_id'], 'arm': arm, 'source_open_defects': defects})
    receipt = {'status': 'LOCKED_CANONICAL_SOURCE_GEOMETRY_VERIFIED', 'outcomes_sha256': lock['outcomes_sha256'],
               'source_audit_sha256': file_hash(audit_path), 'counts': dict(counts), 'records': records,
               'scope': 'ID, exact quote, table/cell coordinate, recorded route boxes and PNG identity; semantic support requires separate review',
               'Gold_reads': 0, 'FPT_reads': 0, 'provider_calls': 0}
    exclusive(RUN_ROOT / 'source_geometry_verification.json', receipt)
    print(json.dumps({k: v for k, v in receipt.items() if k != 'records'}))


if __name__ == '__main__':
    main()
