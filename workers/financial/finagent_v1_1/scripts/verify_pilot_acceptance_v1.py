"""Technical acceptance of the current internal pilot, without generation.

No /answer or /search requests, model calls, Gold/FPT reads, live approval or
correction events are allowed. Human acceptance remains a separate blank record.
"""
from collections import Counter
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import sys
import time
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / 'runs/pilot_finish_20261102_a/acceptance'
sys.dont_write_bytecode = True
sys.path[:0] = [str(ROOT / 'src'), str(ROOT / 'scripts')]


def sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def load(path):
    return json.loads(Path(path).read_text(encoding='utf8'))


def write(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open('x', encoding='utf8') as stream:
        json.dump(value, stream, ensure_ascii=False, indent=2, allow_nan=False)
        stream.write('\n')
        stream.flush()
        os.fsync(stream.fileno())


def canonical_snapshot_sha(snapshot):
    payload = json.dumps(snapshot, ensure_ascii=True, allow_nan=False, sort_keys=True,
                         separators=(',', ':')) + '\n'
    return hashlib.sha256(payload.encode('utf8')).hexdigest()


class LocalReads:
    def __init__(self, access):
        import requests
        parsed = urlsplit(access['url'])
        assert parsed.scheme == 'http' and parsed.hostname == '127.0.0.1' and parsed.port == 8788
        assert not parsed.query and not parsed.fragment and not parsed.username
        self.base = access['url'].rstrip('/')
        self.session = requests.Session()
        self.session.trust_env = False
        self.session.headers['Connection'] = 'close'
        self.tokens = {'analyst': access['api_key'], 'reviewer': access['reviewer_api_key']}
        self.last = 0
        self.events = []

    def request(self, method, path, *, role='analyst', expected=200, body=None, headers=None, stream=False):
        assert path.startswith('/') and not path.startswith('//')
        assert not re.match(r'/v1/(answer|search)(?:[/?]|$)', path)
        # The sole permitted POST is source display or an explicitly role-denied
        # analyst review attempt. Neither may become a real human event.
        assert method == 'GET' or path == '/v1/source-highlight' or (
            method == 'POST' and path.endswith('/events') and role == 'analyst' and expected == 403)
        supplied = dict(headers or {})
        if role is not None:
            supplied['Authorization'] = 'Bearer ' + self.tokens[role]
        for attempt in range(2):
            time.sleep(max(0, 3.2 - (time.monotonic() - self.last)))
            began = time.monotonic()
            response = self.session.request(method, self.base + path, headers=supplied,
                json=body, timeout=45, allow_redirects=False, stream=stream)
            self.last = time.monotonic()
            if response.status_code != 429:
                break
            response.close()
            print('Waiting for existing local read-rate window; no generation will be retried.', flush=True)
            for _ in range(6):
                time.sleep(10)
        self.events.append({'method': method, 'path': path, 'role': role or 'unauthenticated',
                            'http_status': response.status_code, 'seconds': time.monotonic() - began})
        assert response.status_code == expected, (path, response.status_code, expected)
        assert response.headers.get('cache-control') == 'no-store'
        assert response.headers.get('x-content-type-options') == 'nosniff'
        return response

    def close(self):
        self.session.close()


def inspect_snapshot(detail, original):
    snapshot, result = detail['snapshot'], detail['snapshot']['result']
    digest = canonical_snapshot_sha(snapshot)
    assert detail['snapshot_sha256'] == digest == detail['draft_id'].split('-', 1)[1]
    assert result['request_id'] == original['request_id'] == snapshot['request_id']
    assert result['question'] == original['result']['question'] == snapshot['question']
    for key in ('answer_text', 'raw_model_output', 'claims', 'citations', 'top5',
                'request_body_sha256', 'context_sha256', 'source_catalog_sha256'):
        assert result[key] == original['result'][key], 'immutable original differs: ' + key
    assert result['retrieval_trace']['query_embedding_fresh'] is True and result['test_double'] is False
    assert result['model'] == 'gemini-3.5-flash-lite' and result['contract_version'] == 'source_id_contract_v1'
    assert result['semantic_answer_verified'] is False and result['automatic_release_authorized'] is False
    assert snapshot['production_verified'] is False and detail['production_verified'] is False
    assert snapshot['requires_human_review'] is True and detail['requires_human_review'] is True
    for citation in result['citations']:
        canonical_input = result['source_catalog'][citation['source_id']]
        assert citation['quote'] == canonical_input['text']
        for key in ('source_document_id', 'page', 'pdf_page', 'table_id', 'cell_id', 'block_id', 'row', 'col'):
            if key in canonical_input:
                assert citation[key] == canonical_input[key]
    return {'request_id': result['request_id'], 'draft_id': detail['draft_id'],
        'document_id': snapshot['document_id'], 'model_status': result['status'],
        'immutable_snapshot_sha256': digest, 'source_citation_count': len(result['citations']),
        'request_body_sha256': result['request_body_sha256'],
        'human_review_status': detail['human_review_status'], 'human_events_observed': len(detail['events']),
        'semantic_accuracy_scored': False}


def run_checks(client, report):
    from finagent_pilot.retrieval import resolve_path
    manifest_path = ROOT / 'configs/pilot_source_manifest.json'
    manifest = load(manifest_path)
    report['input_pins'] = {'configs/pilot_source_manifest.json': sha(manifest_path)}
    ids = {'sawaco_dev', 'acb_dev2', 'hpg_dev3'}
    assert set(manifest['documents']) == ids
    assert client.request('GET', '/health', role=None).json()['production_verified'] is False
    version = client.request('GET', '/v1/layered/status', role=None).json()
    assert version['version'] == 'pilot-a-v4-layered' and version['inference_modified'] is False
    runtime = client.request('GET', '/v1/runtime/status').json()
    assert runtime['model_state'] in {'READY', 'LOADING'}
    report['runtime_observed'] = runtime
    asset = client.request('GET', '/', role=None)
    assert b'/assets/pilot_a_v4/app.js' in asset.content
    assert all(token.encode() not in asset.content for token in client.tokens.values())
    css = client.request('GET', '/assets/pilot_a_v4/style.css', role=None)
    assert b'rgba(24,93,174,.96)' in css.content
    report['served_style_sha256'] = hashlib.sha256(css.content).hexdigest()
    client.request('GET', '/v1/documents', role=None, expected=401)
    client.request('GET', '/v1/runtime/status', role=None, expected=401)
    client.request('GET', '/v1/documents/acb_dev2/pdf', role=None, expected=401)
    analyst = client.request('GET', '/v1/session').json()
    reviewer = client.request('GET', '/v1/session', role='reviewer').json()
    assert analyst['roles'] == ['analyst'] and reviewer['roles'] == ['reviewer']
    assert analyst['principal_id'] != reviewer['principal_id']
    documents = client.request('GET', '/v1/documents').json()['documents']
    assert {doc['document_id'] for doc in documents} == ids
    report['registered_documents'] = documents
    client.request('GET', '/v1/documents/unknown_financial_report/pdf', expected=403)
    client.request('GET', '/v1/documents/acb_dev2/pdf?path=unregistered.pdf', expected=400)
    client.request('GET', '/v1/documents/acb_dev2/pages/0/image', expected=404)
    client.request('GET', '/v1/documents/acb_dev2/pages/8/image?scale=99', expected=400)
    print('Current version, access roles and failure boundaries passed.', flush=True)

    integration = ROOT / 'runs/pilot_a_integration_20261102_a'
    questions = load(integration / 'questions20.json')['questions']
    report['input_pins']['runs/pilot_a_integration_20261102_a/questions20.json'] = sha(integration / 'questions20.json')
    snapshots, references = [], {}
    for index, question in enumerate(questions, 1):
        source = integration / 'live20_after_cache_fix' / question['qa_id']
        original = load(source / 'response.json')['body']
        proof = load(source / 'parity_validation.json')
        report['input_pins'][str((source / 'response.json').relative_to(ROOT))] = sha(source / 'response.json')
        report['input_pins'][str((source / 'parity_validation.json').relative_to(ROOT))] = sha(source / 'parity_validation.json')
        detail = client.request('GET', '/v1/drafts/' + proof['draft_id']).json()
        snapshots.append(inspect_snapshot(detail, original))
        if any(isinstance(item.get('grounding'), dict) and item['grounding'].get('box')
               for item in original['result']['citations']):
            references.setdefault(question['document_id'], (detail, original))
        if index % 5 == 0:
            print(f'Existing immutable live questions verified: {index}/20.', flush=True)
    assert len(snapshots) == 20
    report['existing_live_questions'] = snapshots
    report['integration_model_status_counts'] = dict(Counter(item['model_status'] for item in snapshots))
    summaries = client.request('GET', '/v1/drafts').json()['drafts']
    assert len(summaries) <= 20 and summaries == sorted(summaries,
        key=lambda row: (row['created_at'], row['draft_id']), reverse=True)
    assert all(row['document_id'] in ids and row.get('question') for row in summaries)
    # Observe the most recent actual user draft without generating another.
    latest = client.request('GET', '/v1/drafts/' + summaries[0]['draft_id']).json()
    report['latest_user_draft_observed'] = {'draft_id': latest['draft_id'],
        'request_id': latest['snapshot']['request_id'], 'document_id': latest['snapshot']['document_id'],
        'created_at': latest['snapshot']['created_at'], 'question': latest['snapshot']['question'],
        'model_status': latest['snapshot']['result']['status'], 'human_review_status': latest['human_review_status']}

    pdfs, highlights = [], []
    for document_id in sorted(ids):
        expected_sha = manifest['documents'][document_id]['pdf_sha256']
        response = client.request('GET', '/v1/documents/' + document_id + '/pdf', stream=True)
        digest, total, first = hashlib.sha256(), 0, b''
        try:
            for chunk in response.iter_content(65536):
                digest.update(chunk)
                total += len(chunk)
                assert total <= 134_217_728
                first = (first + chunk)[:32]
        finally:
            response.close()
        assert first.startswith(b'%PDF-') and digest.hexdigest() == expected_sha
        assert response.headers['x-document-sha256'] == expected_sha
        partial = client.request('GET', '/v1/documents/' + document_id + '/pdf',
                                 expected=206, headers={'Range': 'bytes=0-31'})
        assert partial.content == first and partial.headers['content-range'] == f'bytes 0-31/{total}'
        pdfs.append({'document_id': document_id, 'bytes': total, 'sha256': expected_sha,
                     'full_hash_valid': True, 'single_range_valid': True})
        detail, original = references[document_id]
        citations = original['result']['citations']
        selected = next(item for item in citations if item.get('grounding', {}).get('box'))
        located = client.request('POST', '/v1/source-highlight', body={'document_id': document_id,
            'draft_id': detail['draft_id'], 'source_id': selected['source_id']}).json()
        assert located['source_id'] == selected['source_id'] and located['source_document_id'] == selected['source_document_id']
        assert located['pdf_page'] == selected['pdf_page'] and located['status'] == 'LOCATED'
        assert located['context_regions'] and located['evidence_regions']
        assert located['document_sha256'] == expected_sha and located['semantic_answer_verified'] is False
        registry_path = resolve_path(manifest['documents'][document_id]['registry_path'], ROOT)
        registry_sha = next(value for name, value in manifest['documents'][document_id]['input_pins'].items()
                            if resolve_path(name, ROOT) == registry_path)
        assert sha(registry_path) == registry_sha
        rows = {row['source_unit_id']: row for row in (json.loads(line) for line in registry_path.read_text(encoding='utf8').splitlines() if line.strip())}
        for context in located['context_regions']:
            parent = rows[context['source_id']]
            assert parent['page'] == located['pdf_page'] and parent['source_document_id'] == selected['source_document_id']
            box = parent['grounding']['box']
            assert context['boxes'] == [dict(left=box['xmin'], top=box['ymin'], right=box['xmax'], bottom=box['ymax'])]
        page = client.request('GET', f'/v1/documents/{document_id}/pages/{located["pdf_page"]}/image')
        assert page.headers['content-type'].startswith('image/png') and page.content.startswith(b'\x89PNG\r\n\x1a\n')
        assert page.headers['x-document-sha256'] == expected_sha
        highlights.append({'document_id': document_id, 'draft_id': detail['draft_id'],
            'selected_source_id': selected['source_id'], 'physical_pdf_page': located['pdf_page'],
            'context_source_ids': [row['source_id'] for row in located['context_regions']],
            'evidence_source_ids': [row['source_id'] for row in located['evidence_regions']],
            'exact_registry_boxes_valid': True, 'render_valid': True})
    report['registered_pdf_checks'], report['source_display_checks'] = pdfs, highlights
    print('Three full PDF hashes/ranges and canonical two-layer source displays passed.', flush=True)

    target = latest
    path = '/v1/drafts/' + target['draft_id']
    before = client.request('GET', path).json()
    rejected = client.request('POST', path + '/events', expected=403,
        body={'expected_revision': before['revision'], 'action': 'confirm'})
    assert rejected.json()['detail'] == 'EXPLICIT_REVIEWER_REQUIRED'
    after = client.request('GET', path).json()
    assert before['snapshot'] == after['snapshot'] and before['revision'] == after['revision']
    assert before['events'] == after['events']
    report['live_review_guard'] = {'analyst_confirmation_http': 403, 'live_events_added': 0,
        'snapshot_and_history_unchanged': True, 'human_approvals': 0}
    report['final_runtime_observed'] = client.request('GET', '/v1/runtime/status').json()
    report['new_generation_requests'] = 0
    report['new_query_embeddings'] = 0
    report['Gemini_calls_by_verifier'] = 0
    report['human_review_events_created'] = 0


def main():
    assert not (OUT / 'technical_acceptance.json').exists(), 'retain prior acceptance report'
    report = {'created_at': datetime.now(timezone.utc).isoformat(), 'status': 'IN_PROGRESS',
        'scope': 'LOCAL_INTERNAL_COPILOT_THREE_REGISTERED_DEV_REPORTS', 'human_accepted': False,
        'semantic_accuracy_scored': False, 'production_approved': False, 'FPT_opened': False,
        'Gold_content_read': False, 'quality_decision_unchanged': 'NO_GO_M2_QUALITY'}
    client = None
    try:
        client = LocalReads(load(ROOT / '.runtime_cache/pilot_a_v1/demo_access.json'))
        run_checks(client, report)
        report['status'] = 'TECHNICAL_PILOT_CHECKS_PASS_HUMAN_ACCEPTANCE_PENDING'
    except Exception as exc:
        report['status'] = 'TECHNICAL_PILOT_CHECKS_FAILED'
        # No exception detail from HTTP libraries is persisted; credentials are
        # not allowed in diagnostic artifacts.
        report['failure'] = {'error_type': type(exc).__name__, 'detail': str(exc) if isinstance(exc, AssertionError) else 'Inspect sanitized service audit.'}
    finally:
        if client is not None:
            report['http_events'] = client.events
            client.close()
        write(OUT / 'technical_acceptance.json', report)
    print(json.dumps({'status': report['status'], 'human_accepted': False,
                      'production_approved': False, 'new_generation_requests': 0}), flush=True)
    return 0 if report['status'].startswith('TECHNICAL_PILOT_CHECKS_PASS') else 1


if __name__ == '__main__':
    raise SystemExit(main())
