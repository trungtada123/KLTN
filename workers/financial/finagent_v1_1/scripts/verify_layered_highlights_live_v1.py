"""Verify canonical parent/evidence display on saved drafts, never generation."""
from collections import Counter
from datetime import datetime, timezone
from io import BytesIO
import hashlib
import json
from pathlib import Path
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
sys.dont_write_bytecode = True
sys.path[:0] = [str(ROOT / 'src'), str(ROOT / 'scripts')]
OUT = ROOT / 'runs/pilot_layered_highlight_20261102_a'


def load(path):
    return json.loads(Path(path).read_text(encoding='utf8'))


def sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def write(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open('x', encoding='utf8') as stream:
        json.dump(value, stream, ensure_ascii=False, indent=2, allow_nan=False)
        stream.write('\n')


def main():
    import requests
    from PIL import Image, ImageDraw, ImageFont
    from finagent_pilot.engine import CandidateAEngine
    from finagent_pilot.retrieval import resolve_path
    from finagent_pilot_visual.geometry import source_location
    from finagent_pilot_layered.context import build_layers

    assert not (OUT / 'live_validation.json').exists(), 'retain prior receipt'
    access = load(ROOT / '.runtime_cache/pilot_a_v1/demo_access.json')
    session = requests.Session()
    session.trust_env = False
    session.headers.update({'Authorization': 'Bearer ' + access['api_key'], 'Connection': 'close'})
    base, last = access['url'].rstrip('/'), [0]
    http, records, previews = [], [], []

    def request(method, path, *, body=None, expected=200, auth=True):
        assert not path.startswith(('/v1/answer', '/v1/search'))
        for attempt in range(2):
            time.sleep(max(0, 2.3 - (time.monotonic() - last[0])))
            client = session if auth else requests
            response = client.request(method, base + path, json=body, timeout=45)
            last[0] = time.monotonic()
            if response.status_code != 429:
                break
            for _ in range(6):
                time.sleep(10)
        http.append({'method': method, 'path': path, 'status': response.status_code})
        assert response.status_code == expected, (path, response.status_code)
        assert response.headers['cache-control'] == 'no-store'
        return response

    assert request('GET', '/v1/layered/status').json()['version'] == 'pilot-a-v4-layered'
    assert b'/assets/pilot_a_v4/app.js' in request('GET', '/').content
    model_states = [request('GET', '/v1/runtime/status').json()]
    doc_ids = ['sawaco_dev', 'acb_dev2', 'hpg_dev3']
    engines = {name: CandidateAEngine(ROOT, name, provider=None) for name in doc_ids}
    qs = load(ROOT / 'runs/pilot_a_integration_20261102_a/questions20.json')['questions']
    samples = {'sawaco_dev': 'PILOT_A_006', 'acb_dev2': 'PILOT_A_008', 'hpg_dev3': 'PILOT_A_016'}
    rendered = set()
    first_request = None
    for question in qs:
        body = load(ROOT / 'runs/pilot_a_integration_20261102_a/live20_after_cache_fix' /
                    question['qa_id'] / 'response.json')['body']
        result, doc_id, draft_id = body['result'], question['document_id'], body['review']['draft_id']
        engine = engines[doc_id]
        for citation in result['citations']:
            arguments = {'document_id': doc_id, 'draft_id': draft_id, 'source_id': citation['source_id']}
            first_request = first_request or arguments
            response = request('POST', '/v1/source-highlight', body=arguments).json()
            page, geometry = response['pdf_page'], response['page_geometry']
            expected = build_layers(engine, result, citation['source_id'], page_count=geometry['page_count'])
            assert all(response[key] == value for key, value in expected.items())
            original = source_location(citation, page_count=geometry['page_count'])
            assert response['boxes'] == original['boxes'] and response['status'] == original['status']
            assert response['inference_modified'] is False and response['semantic_answer_verified'] is False
            for context in response['context_regions']:
                parent = engine._canonical_sources[context['source_id']]
                parent_location = source_location(parent, page_count=geometry['page_count'])
                assert context['pdf_page'] == page and context['boxes'] == parent_location['boxes']
                for child_id in context['child_source_ids']:
                    child = engine._canonical_sources[child_id]
                    assert parent['source_document_id'] == child['source_document_id']
                    assert child['pdf_page'] == parent['pdf_page']
                    if child.get('locator_precision') == 'CELL':
                        assert child['table_id'] == parent['source_id']
            cited_ids = {item['source_id'] for item in result['citations']}
            for evidence in response['evidence_regions']:
                assert evidence['source_id'] in cited_ids or evidence['source_id'] == citation['source_id']
                exact = source_location(engine._canonical_sources[evidence['source_id']], page_count=geometry['page_count'])
                assert evidence['pdf_page'] == page and evidence['boxes'] == exact['boxes']
            records.append({'qa_id': question['qa_id'], 'document_id': doc_id, 'source_id': citation['source_id'],
                'draft_id': draft_id, 'page': page, 'status': response['status'],
                'context_source_ids': [r['source_id'] for r in response['context_regions']],
                'evidence_source_ids': [r['source_id'] for r in response['evidence_regions']],
                'evidence_labels': [r['label'] for r in response['evidence_regions']],
                'related_pages': response['related_pages'], 'group_kind': response['group_kind']})
            if question['qa_id'] == samples[doc_id] and doc_id not in rendered:
                image = request('GET', f'/v1/documents/{doc_id}/pages/{page}/image')
                assert image.content.startswith(b'\x89PNG\r\n\x1a\n')
                picture = Image.open(BytesIO(image.content)).convert('RGBA')
                overlay = Image.new('RGBA', picture.size)
                draw = ImageDraw.Draw(overlay)
                font = ImageFont.truetype('/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf', 14)
                for kind, regions in (('context', response['context_regions']), ('evidence', response['evidence_regions'])):
                    for region in regions:
                        for box in region['boxes']:
                            rect = [box['left'] * picture.width, box['top'] * picture.height,
                                    box['right'] * picture.width, box['bottom'] * picture.height]
                            draw.rectangle(rect, fill=(70, 160, 220, 18) if kind == 'context' else (255, 216, 60, 60),
                                outline=(60, 145, 195, 215) if kind == 'context' else (175, 122, 0, 230),
                                width=3 if kind == 'context' else 2)
                            # The application keeps source labels in an external
                            # legend; do not paint letters over financial values.
                output = OUT / 'previews' / f'{doc_id}_p{page:03d}_live_layered.png'
                output.parent.mkdir(parents=True, exist_ok=True)
                data = BytesIO()
                Image.alpha_composite(picture, overlay).convert('RGB').save(data, format='PNG')
                if output.exists():
                    assert output.read_bytes() == data.getvalue()
                else:
                    with output.open('xb') as stream:
                        stream.write(data.getvalue())
                previews.append({'document_id': doc_id, 'page': page, 'selected_source_id': citation['source_id'],
                    'path': str(output.relative_to(ROOT)), 'image_sha256': hashlib.sha256(image.content).hexdigest(),
                    'context_regions': response['context_regions'], 'evidence_regions': response['evidence_regions']})
                rendered.add(doc_id)
        print(json.dumps({'qa_id': question['qa_id'], 'citation_occurrences_checked': len(records)}), flush=True)
    assert len(records) == 50 and len(rendered) == 3
    request('POST', '/v1/source-highlight', body=first_request, expected=401, auth=False)
    wrong_document = dict(first_request, document_id='hpg_dev3')
    request('POST', '/v1/source-highlight', body=wrong_document, expected=403)
    request('POST', '/v1/source-highlight', body=dict(first_request, source_id='nonexistent_source'), expected=404)
    request('POST', '/v1/source-highlight', body=dict(first_request, context_regions=[]), expected=422)
    # Wait boundedly for exact background encoder load, using only status reads.
    for _ in range(60):
        snapshot = request('GET', '/v1/runtime/status').json()
        model_states.append(snapshot)
        if snapshot['model_state'] == 'READY':
            break
        assert snapshot['model_state'] == 'LOADING'
        time.sleep(5)
    assert model_states[-1]['model_state'] == 'READY'
    pins = load(OUT / 'previous_implementation_pins.json')
    for path, expected in pins.items():
        local_path = resolve_path(path, ROOT)
        assert sha(local_path) == expected, 'prior implementation changed'
    service = ROOT / 'runs/pilot_a_layered_service_20261102_a'
    latest = sorted((service / 'sessions').iterdir())[-1]
    state = load(sorted((service / 'provider' / latest.name / 'states').glob('*.json'))[-1])['state']
    write(OUT / 'live_validation.json', {'created_at': datetime.now(timezone.utc).isoformat(),
        'status': 'PASS_LAYERED_CANONICAL_CONTEXT_AND_EVIDENCE', 'citation_occurrences': 50,
        'location_counts': dict(Counter(row['status'] for row in records)),
        'with_parent_context': sum(bool(row['context_source_ids']) for row in records),
        'multiple_visible_evidence': sum(len(row['evidence_source_ids']) > 1 for row in records),
        'no_inferred_enclosing_context': True, 'prior_implementation_hashes_checked': len(pins),
        'new_generation_requests': 0, 'new_Gemini_calls_by_verifier': 0,
        'provider_session_total_observed': state['calls_total'], 'model_ready': True,
        'retrieval_changed': False, 'answer_logic_changed': False, 'human_approval': False,
        'browser_visual_QA': 'UNAVAILABLE_BROWSER_HOST', 'runtime_states': model_states,
        'previews': previews, 'records': records, 'http': http})
    print(json.dumps({'status': 'PASS_LAYERED_CANONICAL_CONTEXT_AND_EVIDENCE', 'citation_occurrences': len(records),
        'with_parent_context': sum(bool(row['context_source_ids']) for row in records)}), flush=True)


if __name__ == '__main__':
    try:
        main()
    except Exception as exc:
        write(OUT / ('failure_' + str(time.time_ns()) + '.json'), {'error_type': type(exc).__name__,
            'detail': str(exc), 'generation_calls': 0})
        raise
