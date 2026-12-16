"""Verify sealed nine-case source transport, geometry and technical persistence.

Before the prediction lock this CLI is read-only and exits with waiting status.
After locking it writes one independent technical receipt; it never calls an
API/provider/model or treats comments as financial acceptance.
"""
from collections import Counter
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import re
import struct
import sys

from finagent_pilot_visual.geometry import source_location

ROOT = Path(__file__).resolve().parents[1]
RUN = ROOT / 'runs/pilot_input_repair_20261104_b'
ATTEMPT = RUN / 'live_attempt_001'
PREREG = RUN / 'preregistration.json'
ARM = 'input_repair'


def read(path):
    return json.loads(path.read_text(encoding='utf8'))


def lines(path):
    return [json.loads(line) for line in path.read_text(encoding='utf8').splitlines() if line]


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def check(condition, reason):
    if not condition:
        raise ValueError('PILOT_FINAL_SOURCE_VERIFICATION:' + reason)


def resolve(path):
    """Resolve registered Windows or WSL workspace paths, without network IO."""
    value = str(path).replace('\\', '/')
    if re.match(r'^/mnt/[a-zA-Z]/', value):
        value = value[5].upper() + ':' + value[6:] if sys.platform == 'win32' else value
    elif re.match(r'^[a-zA-Z]:/', value) and sys.platform != 'win32':
        value = '/mnt/' + value[0].lower() + value[2:]
    target = Path(value)
    if target.is_absolute():
        return target.resolve()
    if value.startswith(ROOT.name + '/'):
        return (ROOT.parent / value).resolve()
    return (ROOT / value).resolve()


def registered_sources(manifest):
    registered, chunks, pins = {}, {}, {}
    for doc, config in manifest['documents'].items():
        check(doc in ('sawaco_dev', 'acb_dev2', 'hpg_dev3'), 'UNREGISTERED_DOCUMENT')
        registered_pins = {resolve(path): digest for path, digest in config['input_pins'].items()}
        for field in ('registry_path', 'chunks_path', 'pdf_path'):
            path = resolve(config[field])
            check(path in registered_pins and sha(path) == registered_pins[path], 'REGISTERED_SOURCE_PIN_DRIFT:' + doc + ':' + field)
            pins[str(path)] = registered_pins[path]
        check(registered_pins[resolve(config['pdf_path'])] == config['pdf_sha256'], 'PDF_MANIFEST_PIN_CONFLICT')
        registry_rows = lines(resolve(config['registry_path']))
        check(all(row['source_document_id'] == config['source_document_id'] for row in registry_rows), 'REGISTRY_DOCUMENT_ID_DRIFT')
        registered[doc] = {row['source_unit_id']: row for row in registry_rows}
        chunks[doc] = {row['chunk_id']: row for row in lines(resolve(config['chunks_path']))}
    return registered, chunks, pins


def verify_catalog_source(source, sid, doc, config, registry, chunks):
    check(source.get('source_id') == sid and source.get('source_document_id') == config['source_document_id'], 'SOURCE_IDENTITY_MISMATCH')
    check(type(source.get('page')) is int and source['page'] == source.get('pdf_page'), 'SOURCE_PAGE_MISMATCH')
    check((source.get('manifest_pdf') or {}).get('sha256') == config['pdf_sha256'], 'SOURCE_PDF_PIN_MISMATCH')
    precision = source.get('locator_precision')
    if precision in ('CELL', 'TABLE', 'BLOCK'):
        check(sid in registry, 'UNKNOWN_CANONICAL_SOURCE:' + sid)
        canonical = registry[sid]
        check(source['text'] == canonical['text'] and source['page'] == canonical['page'], 'SOURCE_QUOTE_OR_PAGE_DRIFT')
        check(source.get('grounding') == canonical.get('grounding'), 'SOURCE_GROUNDING_DRIFT')
        check(source.get('canonical_source_unit_ids') == [sid], 'CANONICAL_ID_LINK_DRIFT')
        if precision == 'CELL':
            check(all(source.get(key) == (canonical.get('table') or {}).get(key)
                      for key in ('table_id', 'row', 'col')), 'CELL_COORDINATE_DRIFT')
    elif precision == 'CHUNK_PAGE':
        check(sid in chunks, 'UNKNOWN_CANONICAL_CHUNK:' + sid)
        chunk = chunks[sid]
        check(source['text'] == chunk['content'] and source['page'] == chunk['page'], 'CANONICAL_CHUNK_QUOTE_OR_PAGE_DRIFT')
        identities = source.get('canonical_source_unit_ids') or []
        check(identities == chunk.get('source_block_ids') and identities, 'CHUNK_SOURCE_LINK_DRIFT')
        check(all(identity in registry and registry[identity]['page'] == source['page'] for identity in identities), 'CHUNK_CANONICAL_OWNER_DRIFT')
        check(source.get('grounding') is None, 'CHUNK_PAGE_MUST_NOT_INVENT_BOX')
    else:
        check(False, 'UNSUPPORTED_LOCATOR_PRECISION:' + str(precision))


def verify_review(row, payload, result, review_root):
    initial = payload.get('review') or {}
    draft_id = initial.get('draft_id')
    check(isinstance(draft_id, str) and re.fullmatch(r'[a-f0-9]{32}-[a-f0-9]{64}', draft_id), 'INVALID_REVIEW_DRAFT_ID')
    technical = row.get('technical_review') or {}
    check(technical.get('status') == 'COMMENT_PERSISTED'
          and technical.get('event_http_status') == technical.get('get_http_status') == 200
          and technical.get('draft_id') == draft_id and technical.get('human_confirmed') is False,
          'TECHNICAL_REVIEW_NOT_PERSISTED')
    check(initial.get('human_review_status') == 'PENDING_HUMAN_REVIEW'
          and initial.get('production_verified') is False
          and initial.get('automatic_release_authorized') is False, 'REVIEW_WAS_NOT_PENDING')
    directory = review_root / 'local' / draft_id
    snapshot_path = directory / 'snapshot.json'
    snapshot = read(snapshot_path)
    snapshot_sha = sha(snapshot_path)
    check(snapshot_sha == draft_id.split('-', 1)[1] == initial.get('snapshot_sha256')
          and snapshot_sha == technical.get('before_revision'), 'REVIEW_SNAPSHOT_HASH_DRIFT')
    check(snapshot.get('document_id') == row['document_id'] and snapshot.get('tenant_id') == 'local'
          and snapshot.get('result') == result, 'REVIEW_SNAPSHOT_RESULT_DRIFT')
    check(snapshot.get('production_verified') is False and snapshot.get('automatic_release_authorized') is False,
          'REVIEW_SNAPSHOT_HAS_RELEASE_FLAGS')
    revision, event_hashes = snapshot_sha, []
    for sequence, path in enumerate(sorted((directory / 'events').glob('*.json')), 1):
        event = read(path)
        digest = sha(path)
        check(path.name == f'{sequence:04d}-{digest}.json' and event.get('sequence') == sequence
              and event.get('previous_revision') == revision and event.get('draft_id') == draft_id
              and event.get('document_id') == row['document_id'] and event.get('tenant_id') == 'local',
              'REVIEW_EVENT_CHAIN_DRIFT')
        check(event.get('action') == 'comment' and event.get('changes_model_draft') is False
              and event.get('production_verified') is False and event.get('automatic_release_authorized') is False,
              'TECHNICAL_COMMENT_BECAME_FINANCIAL_DECISION')
        check('not financial acceptance or human confirmation' in event.get('comment', ''), 'TECHNICAL_COMMENT_SCOPE_MISSING')
        event_hashes.append(digest)
        revision = digest
    check(event_hashes and revision == technical.get('after_revision') and revision != snapshot_sha,
          'TECHNICAL_COMMENT_REVISION_NOT_PERSISTED')
    return {'draft_id': draft_id, 'snapshot_sha256': snapshot_sha, 'revision': revision,
            'human_review_status': 'PENDING_HUMAN_REVIEW', 'financial_acceptance': False,
            'event_count': len(event_hashes)}


def verify():
    lock_path = ATTEMPT / 'predictions_lock.json'
    if not lock_path.is_file():
        print(json.dumps({'status': 'AWAITING_TEN_INPUT_REPAIR_OUTPUTS_LOCK', 'read_only': True}))
        return 2
    lock = read(lock_path)
    outcome_path = ATTEMPT / 'outcomes.jsonl'
    check(lock.get('status') == 'TEN_INPUT_REPAIR_OUTPUTS_LOCKED'
          and lock.get('case_count') == 10 and lock.get('outcomes_sha256') == sha(outcome_path)
          and lock.get('preregistration_sha256') == sha(PREREG), 'OUTPUT_LOCK_MISMATCH')
    registration = read(PREREG)
    check(registration.get('status') == 'INPUT_REPAIR_REVIEWED_PILOT_PREREGISTERED', 'PREREGISTRATION_STATUS_MISMATCH')
    for name, digest in registration['code_pins'].items():
        check(sha(resolve(name)) == digest, 'PREREGISTERED_PIN_DRIFT:' + name)
    check(sha(RUN / 'cases.jsonl') == registration['cases_sha256']
          and sha(RUN / 'source_expectations.jsonl') == registration['source_expectations_sha256'], 'CASE_OR_EXPECTATION_PIN_DRIFT')
    audit_path = ATTEMPT / 'source_access.jsonl'
    audit = lines(audit_path)
    check(audit and sha(audit_path) == lock['source_audit_sha256']
          and audit[-1].get('event') == 'PILOT_AUDIT_CLOSED' and audit[-1].get('denied_count') == 0
          and lock.get('forbidden_read_attempts') == 0 and lock.get('Gold_reads') == lock.get('FPT_reads') == 0
          and lock.get('expectations_read_during_inference') is False, 'SOURCE_BOUNDARY_NOT_CLEANLY_CLOSED')
    ui_path = ATTEMPT / 'ui_check.json'
    ui = read(ui_path)
    check(ui.get('root_status') == 200 and ui.get('assets') == {'app.js': 200, 'style.css': 200}
          and ui.get('unauthorized_documents_status') == 401, 'UI_OR_UNAUTHORIZED_ACCESS_CHECK_FAILED')
    manifest_path = ROOT / 'configs/pilot_source_manifest.json'
    manifest = read(manifest_path)
    registry, chunks, source_pins = registered_sources(manifest)
    config = read(ROOT / 'configs/pilot_a_dialogue.local.json')
    review_root = resolve(config['review_path'])
    check(review_root.is_relative_to(ROOT), 'REVIEW_ROOT_OUTSIDE_WORKSPACE')
    cases, outcomes = lines(RUN / 'cases.jsonl'), lines(outcome_path)
    check(len(outcomes) == len({row['case_id'] for row in outcomes}) == 10
          and [row['case_id'] for row in outcomes] == registration['case_ids']
          and [row['case_id'] for row in cases] == registration['case_ids'], 'TEN_CASE_IDENTITIES_OR_ORDER_DRIFT')
    counts, records, operational_gaps = Counter(), [], []
    for case, row in zip(cases, outcomes):
        check(all(row.get(key) == case[key] for key in ('case_id', 'document_id', 'question')), 'CASE_INPUT_DRIFT')
        answer = row.get('answer') or {}
        payload = answer.get('payload') or {}
        result = payload.get('result') or {}
        if row.get('status') != 'DRAFT_CAPTURED':
            # Exhausted provider/transport slots remain in the sealed nine-case
            # denominator. Available drafts still receive the strict checks
            # below; a slot with no draft has no citations to manufacture.
            gap = {'case_id': case['case_id'], 'document_id': case['document_id'],
                'status': row.get('status'), 'action': row.get('action'),
                'answer_http_status': answer.get('http_status'),
                'interpret_http_status': (row.get('interpret') or {}).get('http_status'),
                'resolve_http_status': (row.get('resolve') or {}).get('http_status'),
                'error_type': row.get('error_type'), 'source_verification': 'NOT_MEASURED_NO_CAPTURED_DRAFT'}
            operational_gaps.append(gap)
            counts['operational_gaps'] += 1
            if not (payload.get('review') or {}).get('draft_id'):
                check(not result.get('citations') and not row.get('source_open') and not row.get('source_pages'),
                      'UNCAPTURED_SLOT_HAS_ORPHAN_SOURCE_RECORDS')
                check((row.get('technical_review') or {}).get('human_confirmed') is not True,
                      'UNCAPTURED_SLOT_HAS_FINANCIAL_CONFIRMATION')
                records.append({'case_id': case['case_id'], 'arm': ARM,
                    'document_id': case['document_id'], 'measurement_status': 'OPERATIONAL_GAP',
                    'source_verification': 'NOT_MEASURED_NO_CAPTURED_DRAFT',
                    'technical_review_status': (row.get('technical_review') or {}).get('status'),
                    'operational_gap': gap})
                continue
            gap['source_verification'] = 'AVAILABLE_DRAFT_CHECKED_DESPITE_SLOT_STATUS'
        check(row.get('action') == 'SEARCH', 'CAPTURED_DRAFT_ACTION_MISMATCH:' + case['case_id'])
        check(answer.get('http_status') == 200 and isinstance(result.get('status'), str), 'ANSWER_ROUTE_NOT_COMPLETED')
        review = verify_review(row, payload, result, review_root)
        counts['technical_comments_pending_verified'] += 1
        catalogs = result.get('source_catalog') or {}
        citations = result.get('citations') or []
        resolved = (result.get('citation_validation') or {}).get('resolved_citations') or []
        cited_ids, resolved_ids = {citation['source_id'] for citation in citations}, {citation['source_id'] for citation in resolved}
        source_opens = row.get('source_open') or []
        opened_ids = [opened['source_id'] for opened in source_opens]
        check(cited_ids == resolved_ids == set(opened_ids) and len(opened_ids) == len(set(opened_ids)),
              'CITATION_RESOLVED_OPENED_ID_SET_MISMATCH')
        pages = row.get('source_pages') or []
        check(len(pages) == len({page['page'] for page in pages}), 'DUPLICATE_SOURCE_PAGE_RECEIPT')
        pages = {page['page']: page for page in pages}
        opened_pages = set()
        doc, configs = row['document_id'], manifest['documents'][row['document_id']]
        for citation in citations:
            sid = citation['source_id']
            check(sid in catalogs and citation.get('quote') == catalogs[sid].get('text'), 'CITATION_INPUT_QUOTE_DRIFT')
            verify_catalog_source(catalogs[sid], sid, doc, configs, registry[doc], chunks[doc])
            counts['citation_sources_checked'] += 1
        for citation in resolved:
            source = catalogs[citation['source_id']]
            check(citation.get('quote') == source['text'], 'RESOLVED_CITATION_QUOTE_DRIFT')
            check(all(citation.get(key) == source.get(key) for key in ('source_document_id', 'page', 'pdf_page',
                'locator_precision', 'grounding')), 'RESOLVED_CITATION_GEOMETRY_DRIFT')
        for opened in source_opens:
            check(opened.get('http_status') == 200, 'SOURCE_OPEN_NOT_COMPLETED')
            source = catalogs[opened['source_id']]
            location = opened.get('payload') or {}
            geometry = location.get('page_geometry') or {}
            exact = source_location(source, page_count=geometry.get('page_count'))
            check(all(location.get(key) == value for key, value in exact.items()), 'SOURCE_OPEN_CANONICAL_GEOMETRY_DRIFT')
            check(location.get('document_id') == doc and location.get('draft_id') == review['draft_id']
                  and location.get('document_sha256') == configs['pdf_sha256']
                  and geometry.get('page') == location['pdf_page'], 'SOURCE_OPEN_DOCUMENT_IDENTITY_DRIFT')
            check(location.get('semantic_answer_verified') is False and location.get('production_verified') is False,
                  'SOURCE_OPEN_IMPLIED_FINANCIAL_VERIFICATION')
            counts['canonical_geometry_verified'] += 1
            opened_pages.add(location['pdf_page'])
        check(set(pages) == opened_pages, 'SOURCE_PAGE_SET_NOT_EXACT')
        for page_number, page in pages.items():
            check(page.get('http_status') == 200 and page.get('png_valid') is True, 'PNG_ROUTE_NOT_COMPLETED')
            png = ATTEMPT / 'source_pages' / f'{ARM}_{case["case_id"]}_{page_number}.png'
            content = png.read_bytes()
            check(sha(png) == page.get('sha256') and content.startswith(b'\x89PNG\r\n\x1a\n')
                  and content[12:16] == b'IHDR' and len(content) >= 24, 'PNG_HASH_OR_ENCODING_DRIFT')
            check(all(value > 0 for value in struct.unpack('>II', content[16:24])), 'PNG_DIMENSIONS_INVALID')
            counts['source_page_identity_verified'] += 1
        records.append({'case_id': case['case_id'], 'arm': ARM, 'document_id': doc,
            'cited_source_ids': sorted(cited_ids), 'opened_source_ids': sorted(opened_ids),
            'rendered_pages': sorted(pages), 'source_open_defects': [], 'technical_review': review})
    receipt = {'status': 'LOCKED_PARTIAL_CANONICAL_SOURCE_GEOMETRY_VERIFIED' if operational_gaps
            else 'LOCKED_CANONICAL_SOURCE_GEOMETRY_VERIFIED',
        'at': datetime.now(timezone.utc).isoformat(),
        'case_count': 10, 'arm': ARM, 'preregistration_sha256': sha(PREREG),
        'prediction_lock_sha256': sha(lock_path), 'outcomes_sha256': sha(outcome_path),
        'source_audit_sha256': sha(audit_path), 'ui_check_sha256': sha(ui_path), 'ui_checks': ui,
        'verifier_sha256': sha(Path(__file__).resolve()),
        'verifier_in_preregistered_code_pins': Path(__file__).resolve().relative_to(ROOT).as_posix() in registration['code_pins'],
        'registered_source_pins_verified': source_pins, 'counts': dict(counts), 'records': records,
        'operational_gaps': operational_gaps, 'operational_gap_count': len(operational_gaps),
        'all_slots_measured': not operational_gaps,
        'pilot_gate_decision': 'FAIL_OPERATIONAL_GAPS' if operational_gaps else 'REQUIRES_SEPARATE_FINANCIAL_REVIEW',
        'scope': 'Exact source IDs/quotes/coordinates, recorded route geometry, PNG identity, UI/auth receipts '
            'and persisted technical comments. Financial correctness requires separate review.',
        'technical_review_is_financial_acceptance': False, 'human_review_status': 'PENDING_HUMAN_REVIEW',
        'provider_calls': 0, 'BGE_loads': 0, 'Gold_reads': 0, 'FPT_reads': 0}
    with (RUN / ('source_geometry_verification_' + ATTEMPT.name + '.json')).open('x', encoding='utf8') as stream:
        json.dump(receipt, stream, ensure_ascii=False, indent=2)
    print(json.dumps({key: value for key, value in receipt.items() if key not in ('records', 'registered_source_pins_verified')}, ensure_ascii=True))
    return 1 if operational_gaps else 0


if __name__ == '__main__':
    import argparse
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--attempt', choices=['live_attempt_001','live_attempt_002'], required=True)
    args = parser.parse_args()
    ATTEMPT = RUN / args.attempt
    raise SystemExit(verify())
